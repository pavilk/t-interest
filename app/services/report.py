from datetime import UTC, datetime

from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.models import GroupStatus, NotificationKind, Report, ReportStatus, UserRole
from app.repositories.interfaces import GroupRepository, ReportRepository, UserRepository
from app.schemas.report import (
    BannedUserOut,
    CreatedReport,
    CreateGroupReport,
    CreateReport,
    GroupReportOut,
    ReportOut,
    ResolveReport,
)
from app.services.groups import GroupService
from app.services.identity import require_moderator, require_unbanned
from app.services.notifications import NotificationService
from app.services.notifier import ChatEventSink, SessionRevoked


class ReportService:
    def __init__(
        self,
        reports: ReportRepository,
        users: UserRepository,
        groups: GroupRepository,
        events: ChatEventSink,
        group_service: GroupService | None = None,
        notifications: NotificationService | None = None,
    ) -> None:
        self._notifications = notifications
        self._reports = reports
        self._users = users
        self._groups = groups
        self._events = events
        self._group_service = group_service

    async def close_group_report(self, report_id: int, moderator_id: int) -> GroupReportOut:
        report = await self._reports.get_for_update(report_id, group=True)
        if report is None or report.target_group_id is None:
            raise NotFoundError("report_not_found", "Жалоба не найдена")
        if report.status != ReportStatus.PENDING:
            raise ConflictError("report_not_pending", "Жалоба уже рассмотрена")
        assert self._group_service is not None
        moderator = await self._users.get_by_id(moderator_id)
        if moderator is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_moderator(moderator)
        await self._group_service.close(report.target_group_id, moderator_id)
        report.status = ReportStatus.CLOSED
        report.resolved_at = datetime.now(UTC)
        report.resolved_by = moderator_id
        return GroupReportOut.model_validate(report)

    async def banned_users(
        self, limit: int, before_id: int | None, query: str
    ) -> list[BannedUserOut]:
        return [
            BannedUserOut.model_validate(u)
            for u in await self._users.list_banned(limit, before_id, query.strip())
        ]

    async def unban(self, target_id: int, moderator_id: int) -> None:
        users = {
            uid: await self._users.get_by_id_for_update(uid, no_key_update=True)
            for uid in sorted({target_id, moderator_id})
        }
        moderator = users[moderator_id]
        target = users[target_id]
        if moderator is None or target is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_unbanned(moderator)
        require_moderator(moderator)
        target.banned_at = None

    async def create(self, reporter_id: int, data: CreateReport) -> CreatedReport:
        if reporter_id == data.target_user_id:
            raise DomainValidationError("cannot_report_self", "Нельзя пожаловаться на себя")
        if await self._users.get_by_id(data.target_user_id) is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        return await self._add(
            Report(
                reporter_id=reporter_id,
                target_user_id=data.target_user_id,
                reason=data.reason,
                comment=data.comment,
            )
        )

    async def create_for_group(
        self, reporter_id: int, group_id: int, data: CreateGroupReport
    ) -> CreatedReport:
        group = await self._groups.get(group_id)
        if group is None or group.status != GroupStatus.APPROVED:
            raise NotFoundError("group_not_found", "Группа не найдена")
        return await self._add(
            Report(
                reporter_id=reporter_id,
                target_group_id=group_id,
                reason=data.reason,
                comment=data.comment,
            )
        )

    async def _add(self, report: Report) -> CreatedReport:
        report_id = await self._reports.add(report)
        if report_id is None:
            raise ConflictError("report_already_pending", "Жалоба уже ожидает рассмотрения")
        return CreatedReport(id=report_id)

    async def list_for_users(
        self, status: ReportStatus, limit: int, before_id: int | None
    ) -> list[ReportOut]:
        return [
            ReportOut.model_validate(report)
            for report in await self._reports.list(status, limit, before_id)
        ]

    async def resolve(self, report_id: int, moderator_id: int, data: ResolveReport) -> ReportOut:
        report = await self._resolve(report_id, moderator_id, ban=data.action == "ban", group=False)
        return ReportOut.model_validate(report)

    async def list_for_groups(
        self, status: ReportStatus, limit: int, before_id: int | None
    ) -> list[GroupReportOut]:
        return [
            GroupReportOut.model_validate(report)
            for report in await self._reports.list(status, limit, before_id, group=True)
        ]

    async def dismiss_group_report(self, report_id: int, moderator_id: int) -> GroupReportOut:
        report = await self._resolve(report_id, moderator_id, ban=False, group=True)
        return GroupReportOut.model_validate(report)

    async def _resolve(
        self, report_id: int, moderator_id: int, *, ban: bool, group: bool
    ) -> Report:
        report = await self._reports.get_for_update(report_id, group=group)
        if report is None:
            raise NotFoundError("report_not_found", "Жалоба не найдена")
        if report.status != ReportStatus.PENDING:
            raise ConflictError("report_not_pending", "Жалоба уже рассмотрена")

        user_ids = {moderator_id}
        target_user_id = report.target_user_id if ban else None
        if target_user_id is not None:
            user_ids.add(target_user_id)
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
        if target_user_id is not None:
            target = users[target_user_id]
            if target is None:
                raise NotFoundError("user_not_found", "Пользователь не найден")
            if target.role != UserRole.USER:
                raise ConflictError("cannot_ban_moderator", "Нельзя заблокировать модератора")
            if target.banned_at is None:
                target.banned_at = resolved_at
                if self._notifications is not None:
                    await self._notifications.record(
                        target.id,
                        NotificationKind.ACCOUNT_BANNED,
                        f"ban:{target.id}:{resolved_at.isoformat()}",
                    )
                await self._users.revoke_all_auth_sessions(target.id, resolved_at)
                self._events.add(SessionRevoked(user_id=target.id, reason="account_banned"))
            report.status = ReportStatus.BANNED
        else:
            report.status = ReportStatus.DISMISSED
        report.resolved_by = moderator_id
        report.resolved_at = resolved_at
        return report
