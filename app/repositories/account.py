from typing import Protocol

from sqlalchemy import delete, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import CompoundSelect

from app.models import (
    Avatar,
    Chat,
    ChatMember,
    Group,
    GroupMember,
    GroupMemberRole,
    Match,
    User,
    UserAnswer,
    UserInterest,
)
from app.repositories.web_push import SqlPushRepository


class AccountRepository(Protocol):
    async def lock_groups_for_deletion(self, user_id: int) -> None: ...

    async def remove_personal_data(self, user_id: int) -> None: ...


class SqlAccountRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_groups_for_deletion(self, user_id: int) -> None:
        await self._lock_groups(user_id)

    async def _lock_groups(self, user_id: int) -> list[Group]:
        # Prevent create/join/approval from adding an affected group after this scan.
        await self._session.execute(select(func.pg_advisory_xact_lock(7623001, user_id)))
        # Every deletion locks all affected groups, in ID order, even when the
        # departing user is only a member. Ownership is rechecked after waiting.
        affected: CompoundSelect[tuple[int | None]] = union(
            select(GroupMember.group_id).where(GroupMember.user_id == user_id),
            select(Chat.group_id)
            .join(ChatMember)
            .where(ChatMember.user_id == user_id, Chat.group_id.is_not(None)),
            select(Group.id).where(Group.created_by == user_id),
        )
        groups = (
            await self._session.scalars(
                select(Group).where(Group.id.in_(affected)).order_by(Group.id).with_for_update()
            )
        ).all()
        return list(groups)

    async def remove_personal_data(self, user_id: int) -> None:
        for group in await self._lock_groups(user_id):
            await self._transfer_owner(group, user_id)
        await SqlPushRepository(self._session).delete_user(user_id)
        for model in (Avatar, UserAnswer, UserInterest, ChatMember, GroupMember):
            await self._session.execute(delete(model).where(model.user_id == user_id))
        await self._session.execute(
            delete(Match).where(or_(Match.user_a_id == user_id, Match.user_b_id == user_id))
        )

    async def _transfer_owner(self, group: Group, user_id: int) -> None:
        owners = set(
            await self._session.scalars(
                select(GroupMember.user_id).where(
                    GroupMember.group_id == group.id,
                    GroupMember.role == GroupMemberRole.OWNER,
                )
            )
        )
        if user_id not in owners and (owners or group.created_by != user_id):
            return
        # GroupMember is authoritative; legacy demo chats may lack its row.
        candidates = {
            member.user_id: member.joined_at
            for member in await self._session.scalars(
                select(ChatMember)
                .join(Chat)
                .join(User, User.id == ChatMember.user_id)
                .where(
                    Chat.group_id == group.id,
                    ChatMember.user_id != user_id,
                    User.is_deleted.is_(False),
                )
            )
        }
        members = (
            await self._session.scalars(
                select(GroupMember)
                .join(User)
                .where(
                    GroupMember.group_id == group.id,
                    GroupMember.user_id != user_id,
                    User.is_deleted.is_(False),
                )
            )
        ).all()
        candidates.update({member.user_id: member.joined_at for member in members})
        if not candidates:
            return
        successor = min(candidates, key=lambda uid: (candidates[uid], uid))
        existing = next((member for member in members if member.user_id == successor), None)
        if existing is None:
            self._session.add(
                GroupMember(
                    group_id=group.id,
                    user_id=successor,
                    role=GroupMemberRole.OWNER,
                    joined_at=candidates[successor],
                )
            )
        else:
            existing.role = GroupMemberRole.OWNER
        # created_by remains the historical creator, including after deletion.
