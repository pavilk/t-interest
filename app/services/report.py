from datetime import UTC, datetime

from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.models import Report, ReportStatus, UserRole
from app.repositories.interfaces import ReportRepository, UserRepository
from app.schemas.report import CreatedReport, CreateReport, ReportOut, ResolveReport
from app.services.identity import require_moderator, require_unbanned
from app.services.notifier import ChatEventSink, SessionRevoked


class ReportService:
    def __init__(
        self, reports: ReportRepository, users: UserRepository, events: ChatEventSink
    ) -> None:
        self._reports = reports
        self._users = users
        self._events = events

    async def create(self, reporter_id: int, data: CreateReport) -> CreatedReport:
        if reporter_id == data.target_user_id:
            raise DomainValidationError("cannot_report_self", "Нельзя пожаловаться на себя")
        if await self._users.get_by_id(data.target_user_id) is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        report_id = await self._reports.add(
            Report(
                reporter_id=reporter_id,
                target_user_id=data.target_user_id,
                reason=data.reason,
                comment=data.comment,
            )
        )
        if report_id is None:
            raise ConflictError("report_already_pending", "Жалоба уже ожидает рассмотрения")
        return CreatedReport(id=report_id)

    async def list(
        self, status: ReportStatus, limit: int, before_id: int | None
    ) -> list[ReportOut]:
        return [
            ReportOut.model_validate(report)
            for report in await self._reports.list(status, limit, before_id)
        ]

    async def resolve(self, report_id: int, moderator_id: int, data: ResolveReport) -> ReportOut:
        report = await self._reports.get_for_update(report_id)
        if report is None:
            raise NotFoundError("report_not_found", "Жалоба не найдена")
        if report.status != ReportStatus.PENDING:
            raise ConflictError("report_not_pending", "Жалоба уже рассмотрена")

        user_ids = {moderator_id}
        if data.action == "ban":
            user_ids.add(report.target_user_id)
        users = {
            user_id: await self._users.get_by_id_for_update(user_id, no_key_update=True)
            for user_id in sorted(user_ids)
        }
        moderator = users[moderator_id]
        if moderator is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_unbanned(moderator)
        require_moderator(moderator)

        resolved_at = datetime.now(UTC)
        if data.action == "ban":
            target = users[report.target_user_id]
            if target is None:
                raise NotFoundError("user_not_found", "Пользователь не найден")
            if target.role != UserRole.USER:
                raise ConflictError("cannot_ban_moderator", "Нельзя заблокировать модератора")
            if target.banned_at is None:
                target.banned_at = resolved_at
                await self._users.revoke_all_auth_sessions(target.id, resolved_at)
                self._events.add(SessionRevoked(user_id=target.id))
            report.status = ReportStatus.BANNED
        else:
            report.status = ReportStatus.DISMISSED
        report.resolved_by = moderator_id
        report.resolved_at = resolved_at
        return ReportOut.model_validate(report)
