from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.dialects.mysql import dialect
from sqlalchemy.schema import CreateTable

from backend.app.infrastructure.db.database import Base
from backend.app.infrastructure.db.models import (
    AdaptationEventORM,
    AdaptationProfileORM,
    AttemptORM,
    AttemptQuestionORM,
    GenerationJobORM,
    QuestionOptionORM,
    QuestionORM,
    QuestionSourceORM,
    QuizORM,
    SourceORM,
    TopicORM,
)


def test_catalog_schema() -> None:
    expected = {
        "topics": ("external_id",),
        "generation_jobs": ("request_id",),
        "quizzes": ("generation_job_id", "variant"),
        "questions": ("quiz_id", "position"),
        "question_options": ("question_id", "position"),
        "question_sources": ("question_id", "source_id"),
    }
    models = (
        TopicORM,
        SourceORM,
        GenerationJobORM,
        QuizORM,
        QuestionORM,
        QuestionOptionORM,
        QuestionSourceORM,
    )
    for model in models:
        table = Base.metadata.tables[model.__tablename__]
        assert "id" in table.primary_key.columns and not table.c.created_at.nullable
        assert str(CreateTable(table).compile(dialect=dialect()))
        for foreign_key in table.foreign_keys:
            assert foreign_key.ondelete == "RESTRICT"
            assert foreign_key.column.primary_key
        if table.name in expected:
            assert expected[table.name] in {
                tuple(c.name for c in constraint.columns)
                for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint)
            }
    assert SourceORM.__table__.c.metadata.name == "metadata"
    assert SourceORM.source_metadata.key == "source_metadata"
    checks = {
        c.name
        for c in QuestionORM.__table__.constraints
        if isinstance(c, CheckConstraint)
    }
    assert {"ck_question_difficulty", "ck_question_type"} <= checks


def test_gameplay_schema() -> None:
    models = (AttemptORM, AttemptQuestionORM, AdaptationProfileORM, AdaptationEventORM)
    for model in models:
        table = Base.metadata.tables[model.__tablename__]
        assert "id" in table.primary_key.columns
        assert str(CreateTable(table).compile(dialect=dialect()))
        assert all(fk.ondelete == "RESTRICT" for fk in table.foreign_keys)
    snapshots = AttemptQuestionORM.__table__
    assert not snapshots.c.selected_option_id.foreign_keys
    assert snapshots.c.selected_option_id.nullable
    assert not snapshots.c.question_snapshot.nullable
    assert {("attempt_id", "question_id"), ("attempt_id", "shown_position")} <= {
        tuple(c.name for c in constraint.columns)
        for constraint in snapshots.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("user_id", "topic_id") in {
        tuple(c.name for c in constraint.columns)
        for constraint in AdaptationProfileORM.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    }
