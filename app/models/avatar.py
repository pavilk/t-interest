from datetime import datetime

from sqlalchemy import ForeignKey, Index, LargeBinary, false, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column


class Avatar(Base):
    __tablename__ = "avatars"
    __table_args__ = (
        Index("ix_avatars_user_id", "user_id"),
        Index("uq_avatars_current", "user_id", unique=True, postgresql_where=text("is_current")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    image: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    is_current: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = created_at_column()
