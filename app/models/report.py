from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column, str_enum
from app.models.group import Group


class ReportStatus(StrEnum):
    PENDING = "pending"
    DISMISSED = "dismissed"
    BANNED = "banned"
    CLOSED = "closed"


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint("reporter_id <> target_user_id", name="no_self_report"),
        CheckConstraint("(target_user_id IS NULL) <> (target_group_id IS NULL)", name="one_target"),
        Index("ix_reports_status_id", "status", "id"),
        Index(
            "uq_reports_pending_group_pair",
            "reporter_id",
            "target_group_id",
            unique=True,
            postgresql_where=text("status = 'pending' AND target_group_id IS NOT NULL"),
        ),
        Index(
            "uq_reports_pending_pair",
            "reporter_id",
            "target_user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    reporter_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    target_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    target_group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    target_group: Mapped[Group | None] = relationship(lazy="raise")
    reason: Mapped[str] = mapped_column(String(120))
    comment: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[ReportStatus] = mapped_column(
        str_enum(ReportStatus, "report_status"), server_default=ReportStatus.PENDING.value
    )
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at_column()
