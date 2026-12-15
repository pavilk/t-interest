from collections.abc import Sequence

from sqlalchemy import ColumnElement, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Report, ReportStatus


class SqlReportRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, report: Report) -> int | None:
        target_column = Report.target_user_id
        pending = text("status = 'pending'")
        if report.target_group_id is not None:
            target_column = Report.target_group_id
            pending = text("status = 'pending' AND target_group_id IS NOT NULL")
        return await self._session.scalar(
            insert(Report)
            .values(
                reporter_id=report.reporter_id,
                target_user_id=report.target_user_id,
                target_group_id=report.target_group_id,
                reason=report.reason,
                comment=report.comment,
            )
            .on_conflict_do_nothing(
                index_elements=[Report.reporter_id, target_column],
                index_where=pending,
            )
            .returning(Report.id)
        )

    async def list(
        self, status: ReportStatus, limit: int, before_id: int | None, *, group: bool = False
    ) -> Sequence[Report]:
        query = select(Report).where(Report.status == status, self._target_filter(group))
        if group:
            query = query.options(selectinload(Report.target_group))
        if before_id is not None:
            query = query.where(Report.id < before_id)
        return (await self._session.scalars(query.order_by(Report.id.desc()).limit(limit))).all()

    async def get_for_update(self, report_id: int, *, group: bool = False) -> Report | None:
        query = select(Report).where(Report.id == report_id, self._target_filter(group))
        if group:
            query = query.options(selectinload(Report.target_group))
        return await self._session.scalar(query.with_for_update())

    @staticmethod
    def _target_filter(group: bool) -> ColumnElement[bool]:
        return Report.target_group_id.is_not(None) if group else Report.target_group_id.is_(None)
