from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from backend.app.api.dependencies import get_adaptation_service, get_current_user
from backend.app.api.schemas.adaptation import (
    AdaptationEventOut,
    AdaptationHistoryOut,
    ProfileOut,
    ResetRequest,
)
from backend.app.application.services.adaptation_service import AdaptationService
from backend.app.domain.models.quiz import AdaptationProfile
from backend.app.infrastructure.db.models.user import UserORM

router = APIRouter(prefix="/api/adaptation", tags=["Adaptation"])
TopicId = Annotated[int, Path(ge=1, le=2147483647)]


def profile_response(profile: AdaptationProfile) -> ProfileOut:
    return ProfileOut(
        topic_id=profile.topic_id,
        difficulty_level=profile.difficulty_level,
        correct_streak=profile.correct_streak,
        incorrect_streak=profile.incorrect_streak,
        total_answers=profile.total_answers,
        correct_answers=profile.correct_answers,
        accuracy=profile.accuracy,
        updated_at=profile.updated_at,
    )


@router.get("/{topic_id}", response_model=ProfileOut)
async def get_profile(
    topic_id: TopicId,
    user: UserORM = Depends(get_current_user),
    service: AdaptationService = Depends(get_adaptation_service),
) -> ProfileOut:
    return profile_response(await service.profile(user.id, topic_id))


@router.get("/{topic_id}/events", response_model=AdaptationHistoryOut)
async def get_events(
    topic_id: TopicId,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    user: UserORM = Depends(get_current_user),
    service: AdaptationService = Depends(get_adaptation_service),
) -> AdaptationHistoryOut:
    events, total = await service.events(user.id, topic_id, limit, offset)
    return AdaptationHistoryOut(
        items=[AdaptationEventOut.model_validate(event) for event in events],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/{topic_id}/reset", response_model=ProfileOut)
async def reset_profile(
    topic_id: TopicId,
    body: ResetRequest | None = None,
    user: UserORM = Depends(get_current_user),
    service: AdaptationService = Depends(get_adaptation_service),
) -> ProfileOut:
    return profile_response(await service.reset(user.id, topic_id))
