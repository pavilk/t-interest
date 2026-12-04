"""Демо-данные для ручной проверки чата. Все люди и данные вымышленные.

Создаёт офис, трёх пользователей с заполненной анкетой, личный чат Ани и Бориса
и групповой чат «Волейбол» на троих. Повторный запуск ничего не дублирует.

    python -m seeds.demo_chat

Личный чат можно получить и без сида: like через `POST /matches/{user_id}/like`.
Групповой чат и участники группы создаются вместе; Аня становится владельцем.
Сид повторно использует только одобренную демогруппу Ани по волейболу из спортивной
ветки. Чужая активная группа, нерассмотренная/отклонённая демозаявка или скрытый
интерес прерывают запуск с откатом; сначала разрешите конфликт или модерацию.
"""

import asyncio

from sqlalchemy import func, select

from app.core.db import get_outbox, session_scope
from app.core.rate_limit import TokenBucketLimiter
from app.core.security import hash_password
from app.models import (
    ChatMember,
    Group,
    GroupMember,
    GroupMemberRole,
    GroupStatus,
    Interest,
    Office,
    User,
    UserRole,
)
from app.repositories.chat import SqlChatRepository
from app.services.chat import ChatService

PASSWORD = "demo-password-123"
USERS = [
    ("anya@example.com", "Аня Демидова"),
    ("boris@example.com", "Борис Тестов"),
    ("vera@example.com", "Вера Примерова"),
]


async def main() -> None:
    async with session_scope() as session:
        office = await session.scalar(select(Office).where(Office.name == "Демо-офис"))
        if office is None:
            office = Office(city="Екатеринбург", name="Демо-офис")
            session.add(office)
            await session.flush()

        user_ids = []
        for email, name in USERS:
            user = await session.scalar(select(User).where(User.email == email))
            if user is None:
                user = User(
                    email=email,
                    password_hash=hash_password(PASSWORD),
                    name=name,
                    office_id=office.id,
                    role=UserRole.USER,
                    survey_completed=True,
                )
                session.add(user)
                await session.flush()
            user_ids.append(user.id)
        anya, boris, vera = user_ids

        # Names of groups are not unique. Resolve the intended catalogue branch,
        # and never approve an existing hidden interest or application implicitly.
        sport = await session.scalar(
            select(Interest).where(
                func.lower(Interest.name) == "спорт и активный отдых", Interest.parent_id.is_(None)
            )
        )
        if sport is None:
            sport = Interest(name="Спорт и активный отдых")
            session.add(sport)
            await session.flush()
        if not sport.is_approved:
            raise RuntimeError("Demo sport interest must be approved before running this seed")
        volleyball = await session.scalar(
            select(Interest).where(
                func.lower(Interest.name) == "волейбол", Interest.parent_id == sport.id
            )
        )
        if volleyball is None:
            volleyball = Interest(name="Волейбол", parent_id=sport.id)
            session.add(volleyball)
            await session.flush()
        if not volleyball.is_approved:
            raise RuntimeError("Demo volleyball interest must be approved before running this seed")

        group = await session.scalar(
            select(Group).where(
                Group.interest_id == volleyball.id,
                Group.status.in_([GroupStatus.PENDING, GroupStatus.APPROVED]),
            )
        )
        if group is not None:
            if group.created_by != anya or group.status != GroupStatus.APPROVED:
                raise RuntimeError(
                    "Volleyball already has an active group that this seed cannot reuse"
                )
        else:
            rejected_demo = await session.scalar(
                select(Group.id).where(
                    Group.interest_id == volleyball.id,
                    Group.created_by == anya,
                    Group.status == GroupStatus.REJECTED,
                )
            )
            if rejected_demo is not None:
                raise RuntimeError("Demo volleyball group was rejected; resolve moderation first")
            group = Group(
                name="Волейбол",
                description="Играем по средам после работы",
                interest_id=volleyball.id,
                created_by=anya,
                status=GroupStatus.APPROVED,
            )
            session.add(group)
            await session.flush()

        chats = ChatService(
            SqlChatRepository(session), get_outbox(session), TokenBucketLimiter(100, 100)
        )
        direct_id = await chats.ensure_direct_chat(anya, boris)
        group_chat_id = await chats.create_group_chat(group.id, [anya, boris, vera])
        # Also repair demo rows created by the legacy seed, preserving timestamps
        # and an existing owner. Repeated runs do not duplicate either link.
        members = list(
            await session.scalars(select(GroupMember).where(GroupMember.group_id == group.id))
        )
        by_user = {member.user_id: member for member in members}
        for user_id in (anya, boris, vera):
            chat_member = await session.get(ChatMember, (group_chat_id, user_id))
            assert chat_member is not None
            member = by_user.get(user_id)
            if member is None:
                member = GroupMember(
                    group_id=group.id,
                    user_id=user_id,
                    joined_at=chat_member.joined_at,
                    role=GroupMemberRole.MEMBER,
                )
                session.add(member)
                by_user[user_id] = member
            else:
                chat_member.joined_at = member.joined_at
        if not any(member.role == GroupMemberRole.OWNER for member in by_user.values()):
            by_user[anya].role = GroupMemberRole.OWNER

    print(f"Пользователи (пароль {PASSWORD}):")
    for email, name in USERS:
        print(f"  {email} — {name}")
    print(f"Личный чат Ани и Бориса: id={direct_id}; групповой «Волейбол»: id={group_chat_id}")


if __name__ == "__main__":
    asyncio.run(main())
