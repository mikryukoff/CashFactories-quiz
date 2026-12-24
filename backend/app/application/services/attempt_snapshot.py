"""Versioned, validated internal representation of a playable question."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.domain.enums import Difficulty, QuestionType, SourceType
from backend.app.domain.models.material_values import name_key


class SnapshotOption(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int = Field(gt=0)
    text: str = Field(min_length=1)


class SnapshotSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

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


class SnapshotImage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: int
    media_path: str = Field(pattern=r"^[a-f0-9]{64}\.(jpg|png|webp)$")
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    mime: Literal["image/jpeg", "image/png", "image/webp"]
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class QuestionSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    question_id: int
    revision: int = Field(ge=1)
    position: int = Field(ge=1, le=5)
    text: str = Field(min_length=1)
    mechanic: QuestionType
    difficulty: Difficulty
    explanation: str = Field(min_length=1)
    options: tuple[SnapshotOption, ...] = Field(min_length=4, max_length=4)
    correct_option_id: int
    sources: tuple[SnapshotSource, ...] = Field(min_length=1)
    image: SnapshotImage | None

    @model_validator(mode="after")
    def check_structure(self) -> Self:
        ids = {option.id for option in self.options}
        source_ids = {source.id for source in self.sources}
        if (
            len(ids) != 4
            or len({name_key(option.text) for option in self.options}) != 4
            or self.correct_option_id not in ids
            or len(source_ids) != len(self.sources)
            or (self.mechanic == QuestionType.IMAGE_GUESS) != (self.image is not None)
            or (self.image is not None and self.image.source_id not in source_ids)
        ):
            raise ValueError("Invalid snapshot structure")
        return self
