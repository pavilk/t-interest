from typing import Annotated

from fastapi import Depends

from app.core.deps import ChatEventsDep, GroupRepositoryDep, SessionDep, UserRepositoryDep
from app.repositories.report import SqlReportRepository
from app.services.report import ReportService


def get_report_service(
    session: SessionDep, users: UserRepositoryDep, groups: GroupRepositoryDep, events: ChatEventsDep
) -> ReportService:
    return ReportService(SqlReportRepository(session), users, groups, events)


ReportServiceDep = Annotated[ReportService, Depends(get_report_service)]
