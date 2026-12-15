from typing import Annotated

from fastapi import APIRouter, Path, Query, status

from app.core.deps import CurrentUser, Moderator
from app.core.report_deps import ReportServiceDep
from app.models import ReportStatus
from app.schemas.errors import error_responses
from app.schemas.report import (
    CreatedReport,
    CreateGroupReport,
    CreateReport,
    GroupReportOut,
    ReportOut,
    ResolveReport,
)

router = APIRouter(tags=["reports"], responses=error_responses(401, 403))


@router.post(
    "/reports", status_code=status.HTTP_201_CREATED, responses=error_responses(404, 409, 422)
)
async def create_report(
    data: CreateReport, user: CurrentUser, service: ReportServiceDep
) -> CreatedReport:
    return await service.create(user.id, data)


@router.get("/moderation/reports", responses=error_responses(422))
async def list_reports(
    user: Moderator,
    service: ReportServiceDep,
    status: ReportStatus = ReportStatus.PENDING,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before_id: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
) -> list[ReportOut]:
    return await service.list_for_users(status, limit, before_id)


@router.post("/moderation/reports/{report_id}/resolve", responses=error_responses(404, 409, 422))
async def resolve_report(
    report_id: Annotated[int, Path(ge=1, le=2_147_483_647)],
    data: ResolveReport,
    user: Moderator,
    service: ReportServiceDep,
) -> ReportOut:
    return await service.resolve(report_id, user.id, data)


@router.post(
    "/groups/{group_id}/reports",
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(404, 409, 422),
)
async def create_group_report(
    group_id: Annotated[int, Path(ge=1, le=2_147_483_647)],
    data: CreateGroupReport,
    user: CurrentUser,
    service: ReportServiceDep,
) -> CreatedReport:
    return await service.create_for_group(user.id, group_id, data)


@router.get("/moderation/group-reports", responses=error_responses(422))
async def list_group_reports(
    user: Moderator,
    service: ReportServiceDep,
    status: ReportStatus = ReportStatus.PENDING,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before_id: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
) -> list[GroupReportOut]:
    return await service.list_for_groups(status, limit, before_id)


@router.post(
    "/moderation/group-reports/{report_id}/dismiss", responses=error_responses(404, 409, 422)
)
async def dismiss_group_report(
    report_id: Annotated[int, Path(ge=1, le=2_147_483_647)],
    user: Moderator,
    service: ReportServiceDep,
) -> GroupReportOut:
    return await service.dismiss_group_report(report_id, user.id)
