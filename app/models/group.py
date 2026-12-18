from datetime import datetime
from enum import StrEnum

from sqlalchemy import ForeignKey, Index, LargeBinary, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column, str_enum


class GroupStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CLOSED = "closed"


class GroupMemberRole(StrEnum):
    OWNER = "owner"
    MEMBER = "member"


class Group(Base):
    """Пользователям видны только approved; pending — автору и модераторам."""

    __tablename__ = "groups"
    __table_args__ = (
        # одна активная (pending или approved) группа на основной интерес
        Index(
            "uq_groups_active_interest",
            "interest_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'approved')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(1000), server_default="")
    interest_id: Mapped[int] = mapped_column(ForeignKey("interests.id"))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[GroupStatus] = mapped_column(
        str_enum(GroupStatus, "group_status"), server_default=GroupStatus.PENDING.value
    )
    reject_reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = created_at_column()
    version: Mapped[int] = mapped_column(server_default="0")
    avatar_image: Mapped[bytes | None] = mapped_column(LargeBinary)


class GroupChange(Base):
    __tablename__ = "group_changes"
    __table_args__ = (
        Index(
            "uq_group_changes_pending",
            "group_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    base_version: Mapped[int]
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(1000))
    interest_ids: Mapped[list[int]] = mapped_column(JSONB)
    avatar_changed: Mapped[bool] = mapped_column(server_default="false")
    avatar_image: Mapped[bytes | None] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    reject_reason: Mapped[str | None] = mapped_column(String(500))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = created_at_column()


class GroupAdditionalInterest(Base):
    __tablename__ = "group_additional_interests"

    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True
    )
    interest_id: Mapped[int] = mapped_column(ForeignKey("interests.id"), primary_key=True)


class GroupMember(Base):
    __tablename__ = "group_members"

    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    joined_at: Mapped[datetime] = created_at_column()
    role: Mapped[GroupMemberRole] = mapped_column(
        str_enum(GroupMemberRole, "group_member_role"),
        server_default=GroupMemberRole.MEMBER.value,
    )
