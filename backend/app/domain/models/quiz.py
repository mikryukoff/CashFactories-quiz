"""Pure QuizFactory entities and local invariants."""

from dataclasses import dataclass
from datetime import date, datetime

from backend.app.domain.enums import (
    AdaptationEventType,
    AttemptStatus,
    Difficulty,
    GenerationStage,
    GenerationStatus,
    GeneratorType,
    QuestionType,
    QuizStatus,
    SourceStatus,
    SourceType,
)
from backend.app.domain.gameplay import accuracy
from backend.app.domain.models.material_values import name_key


@dataclass(frozen=True, slots=True, kw_only=True)
class Topic:
    external_id: str
    title: str
    description: str
    category: str
    source_url: str
    image_url: str | None
    popularity_value: int
    popularity_rank: int
    popularity_date: date
    fetched_at: datetime
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.external_id.strip() or not self.title.strip():
            raise ValueError("Topic requires an external ID and title")
        if self.popularity_value < 0 or self.popularity_rank < 1:
            raise ValueError("Invalid popularity")


@dataclass(frozen=True, slots=True, kw_only=True)
class Source:
    topic_id: int
    type: SourceType
    title: str
    url: str
    content: str | None
    media_path: str | None
    license: str | None
    author: str | None
    source_metadata: dict[str, object]
    status: SourceStatus
    fetched_at: datetime
    id: int | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class GenerationJob:
    topic_id: int
    user_id: int
    request_id: str
    generator_type: GeneratorType = GeneratorType.RULES
    status: GenerationStatus = GenerationStatus.PENDING
    stage: GenerationStage | None = None
    progress: int = 0
    retry_count: int = 0
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.request_id.strip():
            raise ValueError("Request ID is required")
        if not 0 <= self.progress <= 100 or self.retry_count < 0:
            raise ValueError("Invalid job progress or retries")


@dataclass(frozen=True, slots=True, kw_only=True)
class Quiz:
    topic_id: int
    generation_job_id: int
    title: str
    description: str
    variant: int
    status: QuizStatus = QuizStatus.DRAFT
    revision: int = 1
    updated_at: datetime | None = None
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.variant <= 5:
            raise ValueError("Invalid quiz variant")
        if self.revision < 1:
            raise ValueError("Invalid quiz revision")


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    quiz_id: int
    text: str
    explanation: str
    type: QuestionType
    difficulty: Difficulty
    position: int
    image_source_id: int | None = None
    revision: int = 1
    is_reviewed: bool = False
    updated_at: datetime | None = None
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.position <= 5 or self.revision < 1:
            raise ValueError("Invalid question position or revision")
        Difficulty(self.difficulty)
        if self.type == QuestionType.IMAGE_GUESS and self.image_source_id is None:
            raise ValueError("Image question requires a source")


@dataclass(frozen=True, slots=True, kw_only=True)
class QuestionOption:
    question_id: int
    text: str
    is_correct: bool
    position: int
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.text.strip() or not 1 <= self.position <= 4:
            raise ValueError("Invalid option")


def validate_options(options: tuple[QuestionOption, ...]) -> None:
    """Validate the complete set before saving a question in one transaction."""
    if len(options) != 4 or {o.position for o in options} != {1, 2, 3, 4}:
        raise ValueError("Four distinct option positions are required")
    if len({o.question_id for o in options}) != 1:
        raise ValueError("Options must belong to the same question")
    if len({name_key(o.text) for o in options}) != 4:
        raise ValueError("Option texts must be distinct")
    if sum(o.is_correct for o in options) != 1:
        raise ValueError("Exactly one correct option is required")


@dataclass(frozen=True, slots=True, kw_only=True)
class QuestionSource:
    question_id: int
    source_id: int
    evidence: str
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.evidence.strip():
            raise ValueError("Evidence is required")


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    quiz_id: int
    user_id: int
    started_at: datetime
    status: AttemptStatus = AttemptStatus.ACTIVE
    score: int = 0
    max_score: int = 5
    completed_at: datetime | None = None
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.score <= self.max_score or self.max_score < 1:
            raise ValueError("Invalid attempt score")
        if (self.status == AttemptStatus.COMPLETED) != (self.completed_at is not None):
            raise ValueError("Invalid attempt completion")


@dataclass(frozen=True, slots=True, kw_only=True)
class AttemptQuestion:
    attempt_id: int
    question_id: int
    question_revision: int
    question_snapshot: dict[str, object]
    difficulty: Difficulty
    selected_option_id: int | None = None
    is_correct: bool | None = None
    shown_position: int | None = None
    answered_at: datetime | None = None
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        Difficulty(self.difficulty)
        if self.question_revision < 1:
            raise ValueError("Invalid snapshot revision")
        if self.shown_position is not None and not 1 <= self.shown_position <= 5:
            raise ValueError("Invalid shown position")
        if not self.question_snapshot:
            raise ValueError("Snapshot is required")
        answered = self.answered_at is not None
        if answered != (self.selected_option_id is not None) or answered != (
            self.is_correct is not None
        ):
            raise ValueError("Incomplete answer")
        if answered and self.shown_position is None:
            raise ValueError("Question must be shown before answering")


@dataclass(frozen=True, slots=True, kw_only=True)
class AdaptationProfile:
    user_id: int
    topic_id: int
    difficulty_level: Difficulty = Difficulty.MEDIUM
    correct_streak: int = 0
    incorrect_streak: int = 0
    total_answers: int = 0
    correct_answers: int = 0
    updated_at: datetime | None = None
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        Difficulty(self.difficulty_level)
        if not 0 <= self.correct_answers <= self.total_answers:
            raise ValueError("Invalid answer counters")
        if not 0 <= self.correct_streak < 2 or not 0 <= self.incorrect_streak < 2:
            raise ValueError("Invalid streak")
        if self.correct_streak and self.incorrect_streak:
            raise ValueError("Only one streak can be active")

    @property
    def accuracy(self) -> float:
        return (
            accuracy(self.correct_answers, self.total_answers)
            if self.total_answers
            else 0.0
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class AdaptationEvent:
    profile_id: int
    event_type: AdaptationEventType
    old_difficulty: Difficulty
    new_difficulty: Difficulty
    reason: str
    attempt_question_id: int | None = None
    id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        Difficulty(self.old_difficulty)
        Difficulty(self.new_difficulty)
        if (self.event_type == AdaptationEventType.ANSWER) != (
            self.attempt_question_id is not None
        ):
            raise ValueError("Answer events require an attempt question")
        if not self.reason.strip():
            raise ValueError("Event reason is required")
