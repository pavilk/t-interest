"""Все модели импортируются здесь, чтобы Base.metadata (и Alembic) видел каждую таблицу."""

from app.models.auth_session import AuthSession
from app.models.avatar import Avatar
from app.models.base import Base
from app.models.chat import Chat, ChatMember, ChatType, Message
from app.models.group import (
    Group,
    GroupAdditionalInterest,
    GroupChange,
    GroupMember,
    GroupMemberRole,
    GroupStatus,
)
from app.models.match import Match, MatchStatus
from app.models.notification import Notification, NotificationKind
from app.models.report import Report, ReportStatus
from app.models.survey import (
    AnswerOption,
    Interest,
    Question,
    QuestionType,
    SurveyMigrationState,
    UserAnswer,
    UserInterest,
)
from app.models.user import Office, User, UserRole
from app.models.web_push import PushJob, PushSubscription

__all__ = [
    "AnswerOption",
    "Avatar",
    "AuthSession",
    "Base",
    "Chat",
    "ChatMember",
    "ChatType",
    "Group",
    "GroupAdditionalInterest",
    "GroupChange",
    "GroupMember",
    "GroupMemberRole",
    "GroupStatus",
    "Interest",
    "Match",
    "MatchStatus",
    "Message",
    "Notification",
    "NotificationKind",
    "Office",
    "PushJob",
    "PushSubscription",
    "Question",
    "QuestionType",
    "Report",
    "ReportStatus",
    "SurveyMigrationState",
    "User",
    "UserAnswer",
    "UserInterest",
    "UserRole",
]
