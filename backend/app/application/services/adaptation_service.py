"""Adaptation shares the caller's transaction and never commits separately."""

from dataclasses import replace
from datetime import UTC, datetime

from backend.app.application.exceptions import NotFoundError
from backend.app.domain.difficulty_policy import TransitionReason, apply_answer
from backend.app.domain.enums import AdaptationEventType, Difficulty
from backend.app.domain.models.quiz import AdaptationEvent, AdaptationProfile
from backend.app.infrastructure.db.models.gameplay import (
    AdaptationEventORM,
    AdaptationProfileORM,
)
from backend.app.infrastructure.repositories.adaptation_repository import (
    AdaptationRepository,
)
from backend.app.infrastructure.repositories.topic_repository import TopicRepository


def profile_state(row: AdaptationProfileORM) -> AdaptationProfile:
    return AdaptationProfile(
        id=row.id,
        user_id=row.user_id,
        topic_id=row.topic_id,
        difficulty_level=Difficulty(row.difficulty_level),
        correct_streak=row.correct_streak,
        incorrect_streak=row.incorrect_streak,
        total_answers=row.total_answers,
        correct_answers=row.correct_answers,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class AdaptationService:
    def __init__(
        self, repository: AdaptationRepository, topics: TopicRepository
    ) -> None:
        self.repository = repository
        self.topics = topics

    async def _profile(
        self, user_id: int, topic_id: int, *, for_update: bool = False
    ) -> AdaptationProfileORM | None:
        if await self.topics.get_by_id(topic_id) is None:
            raise NotFoundError("Topic not found")
        return await self.repository.get_profile(
            user_id, topic_id, for_update=for_update
        )

    async def profile(self, user_id: int, topic_id: int) -> AdaptationProfile:
        row = await self._profile(user_id, topic_id)
        return (
            profile_state(row)
            if row
            else AdaptationProfile(user_id=user_id, topic_id=topic_id)
        )

    async def events(
        self, user_id: int, topic_id: int, limit: int, offset: int
    ) -> tuple[list[AdaptationEventORM], int]:
        row = await self._profile(user_id, topic_id)
        if row is None:
            return [], 0
        return await self.repository.event_page(row.id, limit, offset)

    async def reset(self, user_id: int, topic_id: int) -> AdaptationProfile:
        row = await self._profile(user_id, topic_id, for_update=True)
        initial = AdaptationProfile(user_id=user_id, topic_id=topic_id)
        if row is None:
            return initial
        if profile_state(row) != replace(
            initial, id=row.id, created_at=row.created_at, updated_at=row.updated_at
        ):
            await self._save(row, initial, TransitionReason.RESET, None)
        return profile_state(row)

    async def answer_events(
        self, question_ids: list[int], *, replay: bool = False
    ) -> dict[int, AdaptationEventORM]:
        return await self.repository.answer_events(question_ids, replay=replay)

    async def desired_level(self, user_id: int, topic_id: int) -> Difficulty:
        row = await self.repository.get_profile(user_id, topic_id, for_update=True)
        return Difficulty(row.difficulty_level) if row else Difficulty.MEDIUM

    async def record_answer(
        self, user_id: int, topic_id: int, question_id: int, correct: bool
    ) -> AdaptationEventORM:
        row = await self.repository.lock_or_create(user_id, topic_id)
        updated, reason = apply_answer(profile_state(row), correct)
        return await self._save(row, updated, reason, question_id)

    async def _save(
        self,
        row: AdaptationProfileORM,
        updated: AdaptationProfile,
        reason: TransitionReason,
        question_id: int | None,
    ) -> AdaptationEventORM:
        event = AdaptationEvent(
            profile_id=row.id,
            event_type=AdaptationEventType.ANSWER
            if question_id is not None
            else AdaptationEventType.RESET,
            old_difficulty=Difficulty(row.difficulty_level),
            new_difficulty=updated.difficulty_level,
            attempt_question_id=question_id,
            reason=reason.value,
        )
        row.difficulty_level = updated.difficulty_level
        row.correct_streak = updated.correct_streak
        row.incorrect_streak = updated.incorrect_streak
        row.total_answers = updated.total_answers
        row.correct_answers = updated.correct_answers
        return await self.repository.save_transition(
            row,
            AdaptationEventORM(
                profile_id=event.profile_id,
                event_type=event.event_type,
                old_difficulty=event.old_difficulty,
                new_difficulty=event.new_difficulty,
                attempt_question_id=event.attempt_question_id,
                reason=event.reason,
                created_at=datetime.now(UTC).replace(tzinfo=None, microsecond=0),
            ),
        )
