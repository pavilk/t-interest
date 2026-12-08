from typing import Annotated

from fastapi import Depends

from app.core.deps import ChatEventsDep, SessionDep, UserRepositoryDep
from app.repositories.report import SqlReportRepository
from app.services.report import ReportService


def get_report_service(
    session: SessionDep, users: UserRepositoryDep, events: ChatEventsDep
) -> ReportService:
    return ReportService(SqlReportRepository(session), users, events)


ReportServiceDep = Annotated[ReportService, Depends(get_report_service)]
