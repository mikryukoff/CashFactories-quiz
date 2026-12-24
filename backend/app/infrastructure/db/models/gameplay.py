from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.domain.enums import AdaptationEventType, AttemptStatus, Difficulty
from backend.app.infrastructure.db.database import Base, _naive_utcnow


class AttemptORM(Base):
    __tablename__ = "attempts"
    __table_args__ = (
        CheckConstraint(
            "CAST(status AS BINARY) IN ('active', 'completed')",
            name="ck_attempt_status",
        ),
        CheckConstraint(
            "score >= 0 AND max_score >= 1 AND score <= max_score",
            name="ck_attempt_score",
        ),
        CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL) OR "
            "(status = 'active' AND completed_at IS NULL)",
            name="ck_attempt_completion",
        ),
        Index("ix_attempts_user_started", "user_id", "started_at"),
        UniqueConstraint("user_id", "request_id", name="uq_attempt_user_request"),
        CheckConstraint(
            "request_id IS NULL OR (quiz_title IS NOT NULL AND "
            "quiz_revision IS NOT NULL AND quiz_revision >= 1 AND "
            "topic_id IS NOT NULL AND max_score = 5)",
            name="ck_attempt_context",
        ),
    )

    quiz_id: Mapped[int] = mapped_column(
        ForeignKey("quizzes.id", ondelete="RESTRICT"), index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # Nullable context preserves rows created before the public gameplay API.
    request_id: Mapped[str | None] = mapped_column(String(36))
    preview: Mapped[bool] = mapped_column(Boolean, default=False)
    quiz_title: Mapped[str | None] = mapped_column(String(255))
    quiz_revision: Mapped[int | None]
    topic_id: Mapped[int | None] = mapped_column(
        ForeignKey("topics.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[AttemptStatus] = mapped_column(
        Enum(
            AttemptStatus,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_attempt_status",
        ),
        default=AttemptStatus.ACTIVE,
    )
    score: Mapped[int] = mapped_column(default=0)
    max_score: Mapped[int] = mapped_column(default=5)
    started_at: Mapped[datetime] = mapped_column(default=_naive_utcnow)
    completed_at: Mapped[datetime | None]


class AttemptQuestionORM(Base):
    __tablename__ = "attempt_questions"
    __table_args__ = (
        UniqueConstraint("attempt_id", "question_id", name="uq_attempt_question"),
        UniqueConstraint(
            "attempt_id", "shown_position", name="uq_attempt_shown_position"
        ),
        CheckConstraint("question_revision >= 1", name="ck_snapshot_revision"),
        CheckConstraint("difficulty BETWEEN 1 AND 3", name="ck_snapshot_difficulty"),
        CheckConstraint("shown_position BETWEEN 1 AND 5", name="ck_snapshot_position"),
        CheckConstraint(
            "(answered_at IS NULL AND selected_option_id IS NULL "
            "AND is_correct IS NULL) OR "
            "(answered_at IS NOT NULL AND selected_option_id IS NOT NULL "
            "AND is_correct IS NOT NULL AND shown_position IS NOT NULL)",
            name="ck_snapshot_answer",
        ),
        CheckConstraint(
            "JSON_TYPE(question_snapshot) = 'OBJECT'", name="ck_snapshot_object"
        ),
    )

    attempt_id: Mapped[int] = mapped_column(
        ForeignKey("attempts.id", ondelete="RESTRICT")
    )
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="RESTRICT"), index=True
    )
    question_revision: Mapped[int]
    question_snapshot: Mapped[dict[str, object]] = mapped_column(
        JSON(none_as_null=True)
    )
    # The ID belongs to the snapshot. Current options can be edited or replaced.
    selected_option_id: Mapped[int | None]
    is_correct: Mapped[bool | None]
    difficulty: Mapped[int]
    shown_position: Mapped[int | None]
    answered_at: Mapped[datetime | None]


class AdaptationProfileORM(Base):
    __tablename__ = "adaptation_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", "topic_id", name="uq_adaptation_user_topic"),
        CheckConstraint(
            "difficulty_level BETWEEN 1 AND 3", name="ck_profile_difficulty"
        ),
        CheckConstraint(
            "correct_answers >= 0 AND total_answers >= correct_answers",
            name="ck_profile_answers",
        ),
        CheckConstraint(
            "correct_streak BETWEEN 0 AND 1 AND incorrect_streak BETWEEN 0 AND 1 "
            "AND (correct_streak = 0 OR incorrect_streak = 0)",
            name="ck_profile_streaks",
        ),
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    topic_id: Mapped[int] = mapped_column(
        ForeignKey("topics.id", ondelete="RESTRICT"), index=True
    )
    difficulty_level: Mapped[int] = mapped_column(default=Difficulty.MEDIUM)
    correct_streak: Mapped[int] = mapped_column(default=0)
    incorrect_streak: Mapped[int] = mapped_column(default=0)
    total_answers: Mapped[int] = mapped_column(default=0)
    correct_answers: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[datetime] = mapped_column(
        default=_naive_utcnow, onupdate=_naive_utcnow
    )


class AdaptationEventORM(Base):
    __tablename__ = "adaptation_events"
    __table_args__ = (
        CheckConstraint(
            "CAST(event_type AS BINARY) IN ('answer', 'reset')",
            name="ck_event_type",
        ),
        CheckConstraint(
            "old_difficulty BETWEEN 1 AND 3", name="ck_event_old_difficulty"
        ),
        CheckConstraint(
            "new_difficulty BETWEEN 1 AND 3", name="ck_event_new_difficulty"
        ),
        Index("ix_events_profile_created", "profile_id", "created_at"),
    )

    profile_id: Mapped[int] = mapped_column(
        ForeignKey("adaptation_profiles.id", ondelete="RESTRICT")
    )
    attempt_question_id: Mapped[int | None] = mapped_column(
        ForeignKey("attempt_questions.id", ondelete="RESTRICT"),
        unique=True,
    )
    event_type: Mapped[AdaptationEventType] = mapped_column(
        Enum(
            AdaptationEventType,
            native_enum=False,
            values_callable=lambda cls: [e.value for e in cls],
            validate_strings=True,
            create_constraint=False,
            name="ck_event_type",
        )
    )
    old_difficulty: Mapped[int]
    new_difficulty: Mapped[int]
    reason: Mapped[str] = mapped_column(Text)
