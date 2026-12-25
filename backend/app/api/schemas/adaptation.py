from datetime import datetime

from pydantic import BaseModel, ConfigDict

from backend.app.domain.enums import AdaptationEventType, Difficulty


class ResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileOut(BaseModel):
    topic_id: int
    difficulty_level: Difficulty
    correct_streak: int
    incorrect_streak: int
    total_answers: int
    correct_answers: int
    accuracy: float
    updated_at: datetime | None


class AdaptationEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_type: AdaptationEventType
    old_difficulty: Difficulty
    new_difficulty: Difficulty
    reason: str
    created_at: datetime
    attempt_question_id: int | None


class AdaptationHistoryOut(BaseModel):
    items: list[AdaptationEventOut]
    total: int
    limit: int
    offset: int
