from collections.abc import Sequence

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Report, ReportStatus


class SqlReportRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, report: Report) -> int | None:
        return await self._session.scalar(
            insert(Report)
            .values(
                reporter_id=report.reporter_id,
                target_user_id=report.target_user_id,
                reason=report.reason,
                comment=report.comment,
            )
            .on_conflict_do_nothing(
                index_elements=[Report.reporter_id, Report.target_user_id],
                index_where=text("status = 'pending'"),
            )
            .returning(Report.id)
        )

    async def list(
        self, status: ReportStatus, limit: int, before_id: int | None
    ) -> Sequence[Report]:
        query = select(Report).where(Report.status == status)
        if before_id is not None:
            query = query.where(Report.id < before_id)
        return (await self._session.scalars(query.order_by(Report.id.desc()).limit(limit))).all()

    async def get_for_update(self, report_id: int) -> Report | None:
        return await self._session.scalar(
            select(Report).where(Report.id == report_id).with_for_update()
        )
