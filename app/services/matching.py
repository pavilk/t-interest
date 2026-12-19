from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.models import Match, MatchStatus, NotificationKind
from app.repositories.interfaces import MatchRepository
from app.schemas.matching import LikeOut, PersonRecommendationOut, RelationshipOut
from app.schemas.survey import MatchingProfile
from app.schemas.user import PublicProfile
from app.services.chat import ChatService
from app.services.identity import IdentityService
from app.services.notifications import NotificationService
from app.services.survey import SurveyService

OFFICE_BONUS = 0.15
CITY_BONUS = 0.05
CATEGORY_WEIGHT = 0.20
CANDIDATE_LIMIT = 500


def jaccard(a: set[int], b: set[int]) -> float:
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def score(a: MatchingProfile, b: MatchingProfile) -> float:
    bonus = (
        OFFICE_BONUS if a.office_id == b.office_id else (CITY_BONUS if a.city == b.city else 0.0)
    )
    interests = jaccard(a.interest_ids, b.interest_ids)
    categories = jaccard(a.category_ids, b.category_ids)
    return round(interests + CATEGORY_WEIGHT * categories + bonus, 3)


class MatchingService:
    def __init__(
        self,
        matches: MatchRepository,
        survey: SurveyService,
        identity: IdentityService,
        chat: ChatService,
        notifications: NotificationService | None = None,
    ) -> None:
        self._notifications = notifications
        self._matches = matches
        self._survey = survey
        self._identity = identity
        self._chat = chat

    async def like(self, user_id: int, target_id: int) -> LikeOut:
        await self._validate_target(user_id, target_id)
        pair = await self._matches.get_or_create_for_update(user_id, target_id)
        if pair.is_removed:
            raise ConflictError(
                "mutual_restore_required", "Для восстановления нужно согласие обоих"
            )
        created = MatchStatus.ACCEPTED not in (pair.a_status, pair.b_status)
        if created:
            profiles = await self._survey.get_matching_profile([user_id, target_id])
            if user_id not in profiles or target_id not in profiles:
                raise NotFoundError("user_not_found", "Пользователь не найден")
            pair.score = score(profiles[user_id], profiles[target_id])
            if user_id == pair.user_a_id:
                pair.a_status = MatchStatus.ACCEPTED
            else:
                pair.b_status = MatchStatus.ACCEPTED
        # В той же транзакции, что и пара. При повторе создаст чат, если его ещё нет;
        # chat_created уйдёт обоим только после commit.
        chat_id = await self._chat.ensure_direct_chat(pair.user_a_id, pair.user_b_id)
        if created and self._notifications is not None:
            await self._notifications.record(
                target_id,
                NotificationKind.CHAT_CREATED,
                f"match:{pair.id}:created",
                actor_id=user_id,
                chat_id=chat_id,
            )
        return LikeOut(chat_id=chat_id)

    async def skip(self, user_id: int, target_id: int) -> None:
        await self._validate_target(user_id, target_id)
        pair = await self._matches.get_or_create_for_update(user_id, target_id)
        if MatchStatus.ACCEPTED in (pair.a_status, pair.b_status):
            return
        if user_id == pair.user_a_id:
            pair.a_status = MatchStatus.DECLINED
        else:
            pair.b_status = MatchStatus.DECLINED

    async def _validate_target(self, user_id: int, target_id: int) -> None:
        if user_id == target_id:
            raise DomainValidationError("cannot_match_self", "Нельзя создать пару с самим собой")
        await self._identity.lock_active_users([user_id, target_id])
        if not await self._identity.has_completed_survey(target_id):
            raise ConflictError("target_survey_required", "Пользователь ещё не заполнил анкету")

    async def relationship(self, user_id: int, target_id: int) -> RelationshipOut:
        await self._validate_target(user_id, target_id)
        pair = await self._matches.get_pair(user_id, target_id)
        if pair is None or MatchStatus.ACCEPTED not in (pair.a_status, pair.b_status):
            return RelationshipOut(state="none")
        return await self._relationship_out(pair, user_id)

    async def remove(self, user_id: int, target_id: int, expected_version: int) -> None:
        await self._validate_target(user_id, target_id)
        pair = await self._matches.get_or_create_for_update(user_id, target_id)
        if MatchStatus.ACCEPTED not in (pair.a_status, pair.b_status):
            raise ConflictError("not_connected", "Пара ещё не создана")
        version = pair.relationship_version or 0
        if expected_version != version:
            if pair.is_removed and expected_version + 1 == version:
                return
            raise ConflictError(
                "stale_relationship", "Состояние пары изменилось, обновите страницу"
            )
        if pair.is_removed:
            return
        pair.is_removed = True
        pair.relationship_version = version + 1
        pair.a_restore_consent = pair.b_restore_consent = False
        chat_id = await self._chat.ensure_direct_chat(pair.user_a_id, pair.user_b_id)
        await self._chat.relationship_changed(chat_id)
        if self._notifications is not None:
            await self._notifications.record(
                target_id,
                NotificationKind.RELATIONSHIP_REMOVED,
                f"match:{pair.id}:removed:{pair.relationship_version}",
                actor_id=user_id,
                chat_id=chat_id,
            )

    async def restore(
        self, user_id: int, target_id: int, *, expected_version: int, cancel: bool = False
    ) -> RelationshipOut:
        await self._validate_target(user_id, target_id)
        pair = await self._matches.get_or_create_for_update(user_id, target_id)
        if MatchStatus.ACCEPTED not in (pair.a_status, pair.b_status):
            raise ConflictError("not_connected", "Пара ещё не создана")
        if pair.is_removed:
            if expected_version != pair.relationship_version:
                raise ConflictError(
                    "stale_relationship", "Предложение изменилось, обновите страницу"
                )
            if cancel:
                pair.a_restore_consent = pair.b_restore_consent = False
                pair.relationship_version += 1
            elif user_id == pair.user_a_id:
                pair.a_restore_consent = True
            else:
                pair.b_restore_consent = True
            if pair.a_restore_consent and pair.b_restore_consent:
                pair.is_removed = False
                pair.relationship_version += 1
                pair.a_restore_consent = pair.b_restore_consent = False
        result = await self._relationship_out(pair, user_id)
        assert result.chat_id is not None
        await self._chat.relationship_changed(result.chat_id)
        return result

    async def _relationship_out(self, pair: Match, viewer_id: int) -> RelationshipOut:
        return RelationshipOut(
            version=pair.relationship_version or 0,
            state="removed" if pair.is_removed else "active",
            chat_id=await self._chat.ensure_direct_chat(pair.user_a_id, pair.user_b_id),
            my_consent=bool(
                pair.a_restore_consent if viewer_id == pair.user_a_id else pair.b_restore_consent
            ),
            peer_consent=bool(
                pair.b_restore_consent if viewer_id == pair.user_a_id else pair.a_restore_consent
            ),
        )

    async def recommend_people(self, user_id: int, limit: int) -> list[PersonRecommendationOut]:
        excluded = await self._matches.excluded_user_ids(user_id)
        own = (await self._survey.get_matching_profile([user_id])).get(user_id)
        if own is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        candidate_ids = await self._survey.list_matching_candidate_ids(
            own, excluded, CANDIDATE_LIMIT
        )
        if not candidate_ids:
            return []
        # Capture the fields used in both ranking and the response once. Later
        # profile updates must not mix a score with a different set of interests/office.
        users = await self._identity.get_public_profiles(candidate_ids)
        interests = await self._survey.get_matching_interests(list(users))
        profiles = {
            candidate_id: interests[candidate_id].to_profile(user.office.id, user.office.city)
            for candidate_id, user in users.items()
        }
        ranked = sorted(
            ((candidate_id, score(own, profile)) for candidate_id, profile in profiles.items()),
            key=lambda item: (-item[1], item[0]),
        )[:limit]
        selected_ids = [candidate_id for candidate_id, _ in ranked]
        free_answers = await self._survey.get_free_answers(selected_ids)
        return [
            PersonRecommendationOut(
                user=PublicProfile(
                    **users[candidate_id].model_dump(),
                    interests=interests[candidate_id].interests,
                    free_answers=free_answers[candidate_id],
                ),
                score=value,
                common_interests=[
                    i for i in interests[candidate_id].interests if i.id in own.interest_ids
                ],
                common_categories=[
                    c for c in interests[candidate_id].categories if c.id in own.category_ids
                ],
                same_office=profiles[candidate_id].office_id == own.office_id,
            )
            for candidate_id, value in ranked
        ]
