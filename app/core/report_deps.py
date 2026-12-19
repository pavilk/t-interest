from typing import Annotated

from fastapi import Depends

from app.core.deps import (
    ChatEventsDep,
    GroupRepositoryDep,
    GroupServiceDep,
    NotificationServiceDep,
    SessionDep,
    UserRepositoryDep,
)
from app.repositories.report import SqlReportRepository
from app.services.report import ReportService


def get_report_service(
    session: SessionDep,
    users: UserRepositoryDep,
    groups: GroupRepositoryDep,
    events: ChatEventsDep,
    group_service: GroupServiceDep,
    notifications: NotificationServiceDep,
) -> ReportService:
    return ReportService(
        SqlReportRepository(session), users, groups, events, group_service, notifications
    )


ReportServiceDep = Annotated[ReportService, Depends(get_report_service)]
