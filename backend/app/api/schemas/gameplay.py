from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool

from backend.app.api.schemas.adaptation import AdaptationEventOut
from backend.app.api.schemas.quiz import ResourceId
from backend.app.domain.enums import AttemptStatus, Difficulty, QuestionType, SourceType


class AttemptStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    preview: StrictBool = False


class AttemptOut(BaseModel):
    id: int
    quiz_id: int
    status: AttemptStatus
    preview: bool
    score: int
    max_score: int
    total_questions: int
    answered_questions: int
    started_at: datetime


class GameplayOptionOut(BaseModel):
    id: int
    text: str


class NextCompletedOut(BaseModel):
    status: Literal["completed"] = "completed"
    attempt_id: int
    total_questions: int
    answered_questions: int
    score: int
    max_score: int


class NextQuestionOut(BaseModel):
    status: Literal["active"] = "active"
    attempt_id: int
    attempt_question_id: int
    position: int
    total_questions: int
    answered_questions: int
    score: int
    max_score: int
    text: str
    mechanic: QuestionType
    difficulty: Difficulty
    options: list[GameplayOptionOut]
    image_url: str | None


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_question_id: ResourceId
    selected_option_id: ResourceId


class GameplaySourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    type: SourceType
    title: str
    url: str
    evidence: str
    fetched_at: datetime
    fingerprint: str | None
    revision: str | int | None
    license: str | None
    author: str | None
    attribution: str | None
    license_url: str | None


class AnsweredQuestionOut(BaseModel):
    attempt_question_id: int
    difficulty: Difficulty
    adaptation: AdaptationEventOut | None
    selected_option_id: int
    correct_option_id: int
    is_correct: bool
    answered_at: datetime
    explanation: str
    sources: list[GameplaySourceOut]
    awarded_points: int
    image_url: str | None


class AnswerOut(AnsweredQuestionOut):
    score: int
    max_score: int
    answered_questions: int
    remaining_questions: int
    status: AttemptStatus


class QuestionResultOut(AnsweredQuestionOut):
    position: int
    source_position: int
    question_revision: int
    text: str
    mechanic: QuestionType
    options: list[GameplayOptionOut]


class MechanicStatisticsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mechanic: QuestionType
    total: int
    correct: int
    incorrect: int
    accuracy: float


class AttemptHistoryItem(BaseModel):
    attempt_id: int
    quiz_id: int
    quiz_title: str
    quiz_revision: int
    topic_id: int
    status: AttemptStatus
    preview: bool
    score: int
    max_score: int
    answered_questions: int
    started_at: datetime
    completed_at: datetime | None


class AttemptResultOut(AttemptHistoryItem):
    completed_at: datetime
    correct_answers: int
    incorrect_answers: int
    accuracy: float
    mechanics: list[MechanicStatisticsOut]
    questions: list[QuestionResultOut]


class AttemptHistoryOut(BaseModel):
    items: list[AttemptHistoryItem]
    total: int
    limit: int
    offset: int
