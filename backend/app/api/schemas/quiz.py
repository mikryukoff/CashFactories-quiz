"""Separate safe catalog summaries and editor-only question representations."""

import re
from datetime import datetime
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)

from backend.app.api.schemas.source import SourceOut
from backend.app.application.services.quiz_editor import QuestionChanges
from backend.app.domain.enums import Difficulty, QuestionType, QuizStatus, SourceStatus
from backend.app.domain.models.quiz import QuestionOption, QuestionSource

type Revision = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
type ResourceId = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
type NonBlankText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=15000)
]


class QuizSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    topic_id: int
    title: str
    description: str
    variant: int
    status: QuizStatus
    revision: int
    created_at: datetime
    updated_at: datetime


class EditorSourceOut(SourceOut):
    media_path: str | None = None
    media_url: str | None = None

    @model_validator(mode="after")
    def set_media_url(self) -> "EditorSourceOut":
        if (
            self.status == SourceStatus.READY
            and self.media_path
            and re.fullmatch(r"[a-f0-9]{64}\.(jpg|png|webp)", self.media_path)
        ):
            self.media_url = f"/media/{self.media_path}"
        else:
            self.media_url = None
        return self


class EditorOptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    position: int
    text: str
    is_correct: bool


class EditorEvidenceOut(BaseModel):
    id: int
    source_id: int
    evidence: str
    source: EditorSourceOut


class EditorQuestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    quiz_id: int
    image_source_id: int | None
    text: str
    explanation: str
    type: QuestionType
    difficulty: int
    position: int
    revision: int
    is_reviewed: bool
    created_at: datetime
    updated_at: datetime
    options: list[EditorOptionOut] = Field(default_factory=list)
    sources: list[EditorEvidenceOut] = Field(default_factory=list)
    image_source: EditorSourceOut | None = None


class EditorQuizOut(QuizSummaryOut):
    generation_job_id: int
    questions: list[EditorQuestionOut] = Field(default_factory=list)


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: Revision


class QuizPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: Revision
    title: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
        ]
        | None
    ) = None
    description: Annotated[str, StringConstraints(max_length=15000)] | None = None

    @model_validator(mode="after")
    def validate_fields(self) -> "QuizPatchRequest":
        fields = self.model_fields_set - {"expected_revision"}
        if not fields or any(getattr(self, field) is None for field in fields):
            raise ValueError("Supply at least one non-null editable field")
        return self


class OptionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    position: Annotated[int, Field(strict=True, ge=1, le=4)]
    text: NonBlankText
    is_correct: StrictBool


class EvidencePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: ResourceId
    evidence: NonBlankText


class QuestionPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: Revision
    text: NonBlankText | None = None
    explanation: NonBlankText | None = None
    type: QuestionType | None = None
    difficulty: Annotated[int, Field(strict=True, ge=1, le=3)] | None = None
    image_source_id: ResourceId | None = None
    options: Annotated[list[OptionPatch], Field(min_length=4, max_length=4)] | None = (
        None
    )
    sources: (
        Annotated[list[EvidencePatch], Field(min_length=1, max_length=100)] | None
    ) = None

    @model_validator(mode="after")
    def validate_fields(self) -> "QuestionPatchRequest":
        fields = self.model_fields_set - {"expected_revision"}
        if not fields or any(
            getattr(self, field) is None for field in fields - {"image_source_id"}
        ):
            raise ValueError("Supply editable fields; only image_source_id may be null")
        return self

    def to_changes(self, question_id: int) -> QuestionChanges:
        return QuestionChanges(
            expected_revision=self.expected_revision,
            text=self.text,
            explanation=self.explanation,
            type=self.type,
            difficulty=Difficulty(self.difficulty)
            if self.difficulty is not None
            else None,
            replace_image="image_source_id" in self.model_fields_set,
            image_source_id=self.image_source_id,
            options=tuple(
                QuestionOption(
                    question_id=question_id,
                    text=o.text,
                    position=o.position,
                    is_correct=o.is_correct,
                )
                for o in self.options
            )
            if self.options is not None
            else None,
            sources=tuple(
                QuestionSource(
                    question_id=question_id, source_id=s.source_id, evidence=s.evidence
                )
                for s in self.sources
            )
            if self.sources is not None
            else None,
        )
