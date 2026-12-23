from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Date,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.domain.enums import (
    GenerationStage,
    GenerationStatus,
    GeneratorType,
    QuestionType,
    QuizStatus,
    SourceStatus,
    SourceType,
)
from backend.app.infrastructure.db.database import Base, _naive_utcnow


class TopicORM(Base):
    __tablename__ = "topics"
    __table_args__ = (
        CheckConstraint("popularity_value >= 0", name="ck_topic_popularity"),
        CheckConstraint("popularity_rank >= 1", name="ck_topic_rank"),
        Index("ix_topics_popularity", "popularity_date", "popularity_rank"),
    )

    external_id: Mapped[str] = mapped_column(String(255), unique=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(100))
    source_url: Mapped[str] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)
    popularity_value: Mapped[int] = mapped_column(BigInteger)
    popularity_rank: Mapped[int]
    popularity_date: Mapped[date] = mapped_column(Date)
    fetched_at: Mapped[datetime]


class SourceORM(Base):
    __tablename__ = "sources"
    __table_args__ = (
        CheckConstraint(
            "CAST(type AS BINARY) IN ('article', 'fact', 'image')",
            name="ck_source_type",
        ),
        CheckConstraint(
            "CAST(status AS BINARY) IN ('ready', 'failed')",
            name="ck_source_status",
        ),
        CheckConstraint("JSON_TYPE(metadata) = 'OBJECT'", name="ck_source_metadata"),
    )

    topic_id: Mapped[int] = mapped_column(
        ForeignKey("topics.id", ondelete="RESTRICT"), index=True
    )
    type: Mapped[SourceType] = mapped_column(
        Enum(
            SourceType,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_source_type",
        )
    )
    title: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text)
    content: Mapped[str | None] = mapped_column(Text)
    media_path: Mapped[str | None] = mapped_column(String(1024))
    license: Mapped[str | None] = mapped_column(String(255))
    author: Mapped[str | None] = mapped_column(Text)
    source_metadata: Mapped[dict[str, object]] = mapped_column(
        "metadata", JSON(none_as_null=True)
    )
    status: Mapped[SourceStatus] = mapped_column(
        Enum(
            SourceStatus,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_source_status",
        )
    )
    fetched_at: Mapped[datetime]


class GenerationJobORM(Base):
    __tablename__ = "generation_jobs"
    __table_args__ = (
        CheckConstraint(
            "CAST(status AS BINARY) IN ('pending', 'running', 'completed', 'failed')",
            name="ck_job_status",
        ),
        CheckConstraint(
            "CAST(stage AS BINARY) IN ('fetching_sources', 'loading_media', "
            "'extracting_facts', 'generating_questions', "
            "'validating_questions', 'saving_results')",
            name="ck_job_stage",
        ),
        CheckConstraint(
            "CAST(generator_type AS BINARY) IN ('rules', 'llm')",
            name="ck_job_generator",
        ),
        CheckConstraint("progress BETWEEN 0 AND 100", name="ck_job_progress"),
        CheckConstraint("retry_count >= 0", name="ck_job_retries"),
        Index("ix_jobs_status_created", "status", "created_at"),
    )

    topic_id: Mapped[int] = mapped_column(
        ForeignKey("topics.id", ondelete="RESTRICT"), index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    request_id: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[GenerationStatus] = mapped_column(
        Enum(
            GenerationStatus,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_job_status",
        ),
        default=GenerationStatus.PENDING,
    )
    stage: Mapped[GenerationStage | None] = mapped_column(
        Enum(
            GenerationStage,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_job_stage",
        )
    )
    progress: Mapped[int] = mapped_column(default=0)
    generator_type: Mapped[GeneratorType] = mapped_column(
        Enum(
            GeneratorType,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_job_generator",
        ),
        default=GeneratorType.RULES,
    )
    retry_count: Mapped[int] = mapped_column(default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class QuizORM(Base):
    __tablename__ = "quizzes"
    __table_args__ = (
        CheckConstraint(
            "CAST(status AS BINARY) IN ('draft', 'ready')",
            name="ck_quiz_status",
        ),
        UniqueConstraint("generation_job_id", "variant", name="uq_quiz_job_variant"),
        CheckConstraint("variant BETWEEN 1 AND 5", name="ck_quiz_variant"),
        CheckConstraint("revision >= 1", name="ck_quiz_revision"),
    )

    topic_id: Mapped[int] = mapped_column(
        ForeignKey("topics.id", ondelete="RESTRICT"), index=True
    )
    generation_job_id: Mapped[int] = mapped_column(
        ForeignKey("generation_jobs.id", ondelete="RESTRICT")
    )
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    variant: Mapped[int]
    revision: Mapped[int] = mapped_column(default=1)
    status: Mapped[QuizStatus] = mapped_column(
        Enum(
            QuizStatus,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_quiz_status",
        ),
        default=QuizStatus.DRAFT,
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=_naive_utcnow, onupdate=_naive_utcnow
    )


class QuestionORM(Base):
    __tablename__ = "questions"
    __table_args__ = (
        CheckConstraint(
            "CAST(type AS BINARY) IN ('multiple_choice', 'image_guess')",
            name="ck_question_type",
        ),
        UniqueConstraint("quiz_id", "position", name="uq_question_quiz_position"),
        CheckConstraint("position BETWEEN 1 AND 5", name="ck_question_position"),
        CheckConstraint("difficulty BETWEEN 1 AND 3", name="ck_question_difficulty"),
        CheckConstraint("revision >= 1", name="ck_question_revision"),
    )

    quiz_id: Mapped[int] = mapped_column(ForeignKey("quizzes.id", ondelete="RESTRICT"))
    image_source_id: Mapped[int | None] = mapped_column(
        ForeignKey("sources.id", ondelete="RESTRICT"), index=True
    )
    text: Mapped[str] = mapped_column(Text)
    explanation: Mapped[str] = mapped_column(Text)
    type: Mapped[QuestionType] = mapped_column(
        Enum(
            QuestionType,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_question_type",
        )
    )
    difficulty: Mapped[int]
    position: Mapped[int]
    revision: Mapped[int] = mapped_column(default=1)
    is_reviewed: Mapped[bool] = mapped_column(default=False)
    updated_at: Mapped[datetime] = mapped_column(
        default=_naive_utcnow, onupdate=_naive_utcnow
    )


class QuestionOptionORM(Base):
    __tablename__ = "question_options"
    __table_args__ = (
        UniqueConstraint("question_id", "position", name="uq_option_question_position"),
        CheckConstraint("position BETWEEN 1 AND 4", name="ck_option_position"),
    )

    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="RESTRICT")
    )
    text: Mapped[str] = mapped_column(Text)
    is_correct: Mapped[bool]
    position: Mapped[int]


class QuestionSourceORM(Base):
    __tablename__ = "question_sources"
    __table_args__ = (
        UniqueConstraint("question_id", "source_id", name="uq_question_source"),
    )

    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="RESTRICT")
    )
    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="RESTRICT"), index=True
    )
    evidence: Mapped[str] = mapped_column(Text)
