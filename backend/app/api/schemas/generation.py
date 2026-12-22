from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from backend.app.domain.enums import (
    GenerationStage,
    GenerationStatus,
    GeneratorType,
    QuizStatus,
)


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(
        min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"
    )
    generator_type: GeneratorType = GeneratorType.RULES


class GenerationRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generator_type: GeneratorType | None = None
    expected_retry_count: int | None = Field(default=None, ge=0)


class GeneratedQuizOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    variant: int
    status: QuizStatus


class GenerationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    topic_id: int
    request_id: str
    status: GenerationStatus
    stage: GenerationStage | None
    progress: int
    generator_type: GeneratorType
    retry_count: int
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    quizzes: list[GeneratedQuizOut] = Field(default_factory=list)
